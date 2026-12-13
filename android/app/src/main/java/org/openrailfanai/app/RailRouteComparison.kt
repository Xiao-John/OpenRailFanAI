package org.openrailfanai.app

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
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
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp

internal val RailRouteOption.deltaLabel: String?
    get() = deltaKm?.let { if (it == 0.0) "同里程" else (if (it > 0) "+" else "") + formatRailRouteKm(it) + " km" }

@Composable
internal fun RailRouteComparison(value: RailRouteResult, modifier: Modifier = Modifier, baseUrl: String? = null) {
    val options = value.options
    var selected by remember(value) { mutableIntStateOf(options.indices.firstOrNull {
        it != 0 && options[it].route.status in setOf("success", "partial")
    } ?: 0) }
    val current = options[selected]
    Column(modifier.fillMaxWidth().testTag("rail-comparison"), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        RailCard(contentPadding = PaddingValues(14.dp)) {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                RailCardHeader(value.itinerary, icon = "route", subtitle = "径路对比 · 选择方案查看明细")
                Column(Modifier.fillMaxWidth().selectableGroup(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    options.forEachIndexed { index, option ->
                        val route = option.route
                        val active = index == selected
                        val accent = if (active) RailTheme.accentOnContainer else RailTheme.inkPrimary
                        Row(
                            Modifier.fillMaxWidth().heightIn(min = 48.dp).clip(RoundedCornerShape(12.dp))
                                .background(if (active) RailTheme.accentContainer else RailTheme.surfaceVariant)
                                .selectable(active, role = Role.RadioButton, onClick = { selected = index })
                                .testTag("rail-compare-option-$index").padding(horizontal = 10.dp, vertical = 8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                        ) {
                            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                BasicText(option.label, style = RailTheme.labelStyle(accent))
                                BasicText(if (route.error != null) "未取得径路" else "${route.distanceLabel} · ${route.stations.size} 站",
                                    style = RailTheme.captionStyle(if (active) accent else RailTheme.inkSecondary))
                            }
                            Column(horizontalAlignment = Alignment.End) {
                                BasicText(route.totalDistanceKm?.let { "${formatRailRouteKm(it)} km" } ?: "—",
                                    style = RailTheme.tabularStyle(accent, weight = FontWeight.SemiBold))
                                BasicText(if (index == 0) "基准" else option.deltaLabel ?: "单独列示",
                                    style = RailTheme.captionStyle(if (active) accent else RailTheme.inkSecondary))
                            }
                        }
                    }
                }
                if (selected != 0 && current.overlay.isNotEmpty()) {
                    ComparisonDiagram(current)
                }
                current.sharedKm?.let {
                    BasicText("同向共用轨道 ${formatRailRouteKm(it)} km", style = RailTheme.labelStyle(RailTheme.positive))
                }
                current.differenceNote?.let { BasicText(it, style = RailTheme.cardBodyStyle()) }
                if (current.route.status in setOf("success", "partial")) {
                    val lines = current.route.segments.map { it.lineName }.distinct()
                    if (lines.isNotEmpty()) {
                        val extra = if (lines.size > 4) " 等 ${lines.size} 条" else ""
                        BasicText(lines.take(4).joinToString(" · ") + extra, style = RailTheme.captionStyle())
                    }
                }
            }
        }
        RailRouteCard(current.route, baseUrl = baseUrl)
    }
}

@Composable
private fun ComparisonDiagram(option: RailRouteOption) {
    val colors = mapOf("shared" to RailTheme.positive, "baseline" to RailTheme.accent, "alternative" to RailTheme.warning)
    val all = remember(option) { option.overlay.flatMap { it.points } }
    val surface = RailTheme.surface
    Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(RailTheme.surfaceVariant)
        .padding(10.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            BasicText("轨道对比示意", style = RailTheme.labelStyle())
            BasicText("北 ↑", style = RailTheme.captionStyle())
        }
        Canvas(Modifier.fillMaxWidth().height(162.dp).testTag("rail-comparison-diagram")
            .semantics { contentDescription = "最短径路和${option.label}的共用与分离区段，北朝上" }) {
            val projected = projectRailRoute(all, size.width, size.height, 10.dp.toPx())
            if (projected.isEmpty()) return@Canvas
            val start = projected.first()
            val end = projected[option.overlay.takeWhile { it.role != "alternative" }.sumOf { it.points.size } - 1]
            var cursor = 0
            option.overlay.forEach { piece ->
                val path = Path()
                piece.points.indices.forEach { index ->
                    val point = projected[cursor++]
                    if (index == 0) path.moveTo(point.x, point.y) else path.lineTo(point.x, point.y)
                }
                val alternative = piece.role == "alternative"
                val dash = if (alternative) PathEffect.dashPathEffect(floatArrayOf(5.dp.toPx(), 5.dp.toPx())) else null
                val width = if (alternative) 2.5.dp else 3.5.dp
                drawPath(path, colors.getValue(piece.role), style = Stroke(width.toPx(), cap = StrokeCap.Round,
                    join = StrokeJoin.Round, pathEffect = dash))
            }
            drawCircle(surface, 5.dp.toPx(), start)
            drawCircle(colors.getValue("baseline"), 5.dp.toPx(), start, style = Stroke(2.dp.toPx()))
            drawCircle(surface, 6.dp.toPx(), end)
            drawCircle(colors.getValue("baseline"), 4.dp.toPx(), end)
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly) {
            BasicText("━ 共用", style = RailTheme.captionStyle(colors.getValue("shared")))
            BasicText("━ 最短", style = RailTheme.captionStyle(colors.getValue("baseline")))
            BasicText("┅ 所选", style = RailTheme.captionStyle(colors.getValue("alternative")))
        }
    }
}
