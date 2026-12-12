package org.openrailfanai.app

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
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
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.drawText
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.dp
import kotlin.math.cos
import kotlin.math.min

// A local equirectangular sketch. Use one scale for both axes so that a nearly
// north-south route doesn't stretch to fill the width of a landscape card.
internal fun projectRailRoute(points: List<RailRoutePoint>, width: Float, height: Float, pad: Float): List<Offset> {
    if (points.size < 2 || width <= 2 * pad || height <= 2 * pad) return emptyList()
    val north = points.maxOf { it.latitude }
    val south = points.minOf { it.latitude }
    val east = points.maxOf { it.longitude }
    val west = points.minOf { it.longitude }
    val midLat = (north + south) / 2
    val midLon = (east + west) / 2
    val ratio = cos(Math.toRadians(midLat))
    val scale = min((width - 2 * pad) / ((east - west) * ratio), (height - 2 * pad) / (north - south))
    if (!scale.isFinite() || scale <= 0) return emptyList()
    return points.map {
        Offset(
            (width / 2 + (it.longitude - midLon) * ratio * scale).toFloat(),
            (height / 2 + (midLat - it.latitude) * scale).toFloat(),
        )
    }
}

/** One interactive surface, with accessible adjacent-node controls for dense track sections. */
@Composable
internal fun RailRouteDiagram(value: RailRouteResult) {
    val points = value.geometry
    val markers = remember(value) { value.stops.filter { it.geometryIndex != null && it.geometryIndex in points.indices } }
    if (points.size < 2 || markers.size < 2) return
    var active by remember(value) { mutableIntStateOf(markers.indexOfFirst { it.isVia }.coerceAtLeast(0)) }
    val selected = markers[active]
    val measurer = rememberTextMeasurer()
    val textStyle = RailTheme.captionStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.SemiBold)
    val surface = RailTheme.surface
    val track = RailTheme.accent
    val waypoint = RailTheme.positive
    val grid = RailTheme.accent.copy(alpha = .08f)
    val description = "轨网走向示意，北朝上。当前${selected.name}，可用上一站、下一站查看沿途节点。"
    Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(RailTheme.tileRadius))
        .background(RailTheme.accentContainer.copy(alpha = .52f))) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            BasicText("轨网示意", style = RailTheme.captionStyle())
            BasicText("北 ↑", style = RailTheme.captionStyle())
        }
        Canvas(
            Modifier.fillMaxWidth().height(148.dp).clip(RoundedCornerShape(8.dp))
                .testTag("rail-route-diagram").semantics { contentDescription = description }
                .pointerInput(value) {
                    detectTapGestures { tap ->
                        val diagram = projectRailRoute(points, size.width.toFloat(), size.height.toFloat(), 18.dp.toPx())
                        if (diagram.isNotEmpty()) {
                            active = markers.indices.minBy { i ->
                                (diagram[markers[i].geometryIndex!!] - tap).getDistanceSquared()
                            }
                        }
                    }
                },
        ) {
            val diagram = projectRailRoute(points, size.width, size.height, 18.dp.toPx())
            if (diagram.isEmpty()) return@Canvas
            val step = 36.dp.toPx()
            for (i in 0..(size.width / step).toInt()) {
                drawLine(grid, Offset(step * i, 0f), Offset(step * i, size.height), 1.dp.toPx())
            }
            for (i in 0..(size.height / step).toInt()) {
                drawLine(grid, Offset(0f, step * i), Offset(size.width, step * i), 1.dp.toPx())
            }
            val trace = Path().apply {
                moveTo(diagram.first().x, diagram.first().y)
                for (i in 1..diagram.lastIndex) lineTo(diagram[i].x, diagram[i].y)
            }
            drawPath(trace, surface, style = Stroke(6.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round))
            drawPath(trace, track, style = Stroke(3.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round))
            markers.forEachIndexed { index, stop ->
                val centre = diagram[stop.geometryIndex!!]
                val major = index == 0 || index == markers.lastIndex || stop.isVia
                drawCircle(if (stop.isVia) waypoint else track, (if (major) 5.dp else 2.5.dp).toPx(), centre)
                drawCircle(surface, (if (major) 2.8.dp else 1.dp).toPx(), centre)
            }
            val pin = diagram[selected.geometryIndex!!]
            drawCircle(track.copy(alpha = .2f), 12.dp.toPx(), pin)
            drawCircle(surface, 7.dp.toPx(), pin)
            drawCircle(if (selected.isVia) waypoint else track, 5.dp.toPx(), pin)

            // Label the selected stop first, then endpoints and waypoints if
            // there is room. Loops may put two stops at the same coordinate.
            val placed = mutableListOf<Rect>()
            val labelled = mutableSetOf<String>()
            val gap = 10.dp.toPx()
            val important = (listOf(active, 0, markers.lastIndex) + markers.indices.filter { markers[it].isVia }).distinct()
            val protected = important.map { diagram[markers[it].geometryIndex!!] }
            for (i in important) {
                val stop = markers[i]
                if (!labelled.add(stop.name)) continue
                val location = diagram[stop.geometryIndex!!]
                val label = measurer.measure(stop.name, style = textStyle, maxLines = 1,
                    overflow = TextOverflow.Ellipsis, constraints = Constraints(maxWidth = (size.width * .48f).toInt()))
                val w = label.size.width.toFloat()
                val h = label.size.height.toFloat()
                val right = location.x + gap
                val left = location.x - w - gap
                val y = (location.y - h / 2).coerceIn(0f, (size.height - h).coerceAtLeast(0f))
                val sides = if (location.x < center.x) listOf(left, right) else listOf(right, left)
                val candidates = sides.flatMap { x -> listOf(
                    Offset(x, y), Offset(x, location.y - gap - h), Offset(x, location.y + gap),
                ) }
                val topLeft = candidates.firstOrNull { pos ->
                    val bounds = Rect(pos.x, pos.y, pos.x + w, pos.y + h).inflate(4.dp.toPx())
                    bounds.left >= 0 && bounds.right <= size.width && bounds.top >= 0 && bounds.bottom <= size.height &&
                        placed.none { it.overlaps(bounds) } && protected.none { bounds.inflate(5.dp.toPx()).contains(it) }
                } ?: continue
                val box = Rect(topLeft.x, topLeft.y, topLeft.x + w, topLeft.y + h).inflate(3.dp.toPx())
                placed.add(box)
                drawRoundRect(surface.copy(alpha = .94f), box.topLeft, box.size,
                    cornerRadius = androidx.compose.ui.geometry.CornerRadius(5.dp.toPx()))
                drawText(label, topLeft = topLeft)
            }
        }
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 4.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            RailIconButton("chevron-left", "上一站", onClick = { active = (active - 1).coerceAtLeast(0) }, enabled = active > 0,
                tag = "rail-route-previous-stop", iconSize = 18.dp)
            Column(Modifier.weight(1f).testTag("rail-route-selected-stop"), horizontalAlignment = Alignment.CenterHorizontally) {
                val prefix = when {
                    active == 0 -> "起点"
                    active == markers.lastIndex -> "终点"
                    selected.isVia -> "经由"
                    else -> "途经"
                }
                BasicText("$prefix · ${selected.name}", style = RailTheme.labelStyle(),
                    maxLines = 1, overflow = TextOverflow.Ellipsis)
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    selected.telecode?.let { BasicText(it, style = RailTheme.captionStyle()) }
                    selected.cumulativeKm?.let {
                        BasicText("累计 ${formatRailRouteKm(it)} km", style = RailTheme.captionStyle(RailTheme.accentOnContainer))
                    }
                }
            }
            RailIconButton("chevron", "下一站", onClick = { active = (active + 1).coerceAtMost(markers.lastIndex) }, enabled = active < markers.lastIndex,
                tag = "rail-route-next-stop", iconSize = 18.dp)
        }
    }
}
