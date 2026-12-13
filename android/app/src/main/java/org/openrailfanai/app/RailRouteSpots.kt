package org.openrailfanai.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject

/** Load only after a tap. Switching routes cancels the old request and clears all matches. */
@Composable
internal fun RailRouteSpots(route: RailRouteResult, baseUrl: String) {
    key(route, baseUrl) { StationMatches(route, baseUrl) }
}

@Composable
private fun StationMatches(route: RailRouteResult, baseUrl: String) {
    var open by remember { mutableStateOf(false) }
    var limit by remember { mutableIntStateOf(24) }
    var retry by remember { mutableIntStateOf(0) }
    var result by remember { mutableStateOf<JSONObject?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    RailButton(if (open) "收起沿线机位" else "探索沿线机位", { open = !open }, Modifier.fillMaxWidth(),
        icon = "camera", style = RailButtonStyle.TONAL, tag = "route-spots-toggle")
    if (!open) return
    LaunchedEffect(limit, retry) {
        if (result != null) return@LaunchedEffect
        error = null
        try {
            val response = withContext(Dispatchers.IO) { WorkbenchRepository(baseUrl).routeSpots(route, limit) }
            if (response.optString("status") in setOf("success", "empty")) result = response
            else error = response.optString("message").ifBlank { "沿线机位暂时不可用" }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (failure: Exception) {
            error = failure.message ?: "沿线机位暂时不可用"
        }
    }
    val data = result
    Column(Modifier.fillMaxWidth().testTag("route-spots-panel"), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        when {
            error != null -> RailEmptyState("camera", "未能读取机位资料", body = error, actionLabel = "重试",
                onAction = { error = null; retry++ })
            data == null -> BasicText("正在匹配沿途车站…", style = RailTheme.cardBodyStyle())
            else -> {
                val rows = data.optJSONArray("items")
                val matches = (0 until minOf(rows?.length() ?: 0, limit)).mapNotNull { rows?.optJSONObject(it) }
                    .filter { it.optString("matched_station") in route.stations && it.optString("status") != "fenced_or_closed" }
                if (matches.isEmpty()) {
                    BasicText("当前机位库没有与沿途车站匹配的可展示记录。", style = RailTheme.cardBodyStyle())
                } else {
                    val count = data.optInt("total", matches.size)
                    val groups = matches.groupBy { it.optString("matched_station") }
                    BasicText("沿线机位 · 已列 ${matches.size} / $count 个", style = RailTheme.titleStyle())
                    BasicText("按原文关联车站排序，实际位置和开放情况请以现场为准。", style = RailTheme.captionStyle())
                    groups.entries.forEachIndexed { index, (station, spots) ->
                        var expanded by remember(station) { mutableStateOf(index == 0) }
                        RailButton("$station · ${spots.size} 个机位", { expanded = !expanded }, Modifier.fillMaxWidth(),
                            icon = if (expanded) "chevron-up" else "chevron-down",
                            style = RailButtonStyle.OUTLINE, tag = "route-spots-station-$index")
                        if (expanded) spots.forEach { spot -> CleanPhotoSpotCard(spot, alongRoute = true) }
                    }
                    if (data.optBoolean("truncated") && limit < 60) {
                        RailButton("查看更多机位", { result = null; limit = 60 }, Modifier.fillMaxWidth(),
                            style = RailButtonStyle.TONAL, tag = "route-spots-more")
                    }
                }
            }
        }
    }
}
